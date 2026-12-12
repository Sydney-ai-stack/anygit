"""Wire ``.gitattributes`` and repo-local git config for detected files."""

from __future__ import annotations

import os
import stat
import subprocess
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


@dataclass(frozen=True)
class WiredAdapter:
    adapter: Adapter
    patterns: tuple[str, ...]


def init_repository(path: Path) -> int:
    """Scan ``path``, then write attributes and local git config.

    Creates the git repository when ``path`` is not already inside one.
    Idempotent: a second run does not duplicate attribute lines. When no
    format adapter matches, ``.gitattributes`` is left absent (or untouched
    if it already exists) and no anygit drivers are configured.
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
        if not wired:
            return 0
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
    except (GitError, OSError) as exc:
        _error(str(exc))
        return 2
    for item in wired:
        print(f"anygit: wired {item.adapter.id}")
    return 0


def detect(root: Path) -> list[WiredAdapter]:
    """Adapters that have at least one qualifying file under ``root``.

    ``.git`` is skipped. Non-regular files are skipped. An ``.asc`` file
    counts only when it starts with ``Version 4`` or contains ``SYMATTR``,
    and then it is wired by its own path. A repo-wide ``*.asc`` pattern is
    never written, so a PGP ``KEYS.asc`` stays untouched.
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
                    pattern = _escape_gitattribute_pattern(
                        file_path.relative_to(root).as_posix()
                    )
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
    return text.startswith("Version 4") or "SYMATTR" in text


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
    elif raw.startswith(b"\xef\xbb\xbf"):
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text


def _looks_utf16_le(raw: bytes) -> bool:
    sample = raw[:64]
    sample = sample[: len(sample) - (len(sample) % 2)]
    if len(sample) < 8:
        return False
    odds = sample[1::2]
    return odds.count(0) >= (len(odds) * 3) // 4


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
    existing: list[str] = []
    if path.exists():
        existing = path.read_text(encoding="utf-8").splitlines()
    seen: set[str] = set()
    output: list[str] = []
    for line in existing:
        pattern = _pattern_token(line)
        if pattern is not None and pattern in drivers:
            output.append(_apply_driver(line, drivers[pattern]))
            seen.add(pattern)
            continue
        output.append(line)
    for pattern in sorted(drivers):
        if pattern not in seen:
            name = drivers[pattern]
            output.append(f"{pattern} diff={name} merge={name}")
    text = "\n".join(output)
    if output:
        text += "\n"
    path.write_text(text, encoding="utf-8")


def configure_adapter(root: Path, adapter: Adapter) -> None:
    """Repo-local textconv and merge driver for ``adapter.id``.

    The adapter id is interpolated into a command git later runs through a
    shell, so anything that is not a shell-safe identifier is refused.
    ``--`` is placed before the filenames git appends. ``recursive`` is the
    built-in binary driver so a criss-cross virtual ancestor does not run
    this driver again and nest conflict markers. textconv is read-only. Phase 1 does
    not install a clean or smudge filter, so committed bytes stay exactly
    as the engineering tool wrote them.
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
            f"anygit merge-driver --format {ident} -- %O %A %B %P",
        ],
    )
    git(root, ["config", "--local", f"merge.{driver}.recursive", "binary"])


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


def _escape_gitattribute_pattern(pattern: str) -> str:
    escaped: list[str] = []
    for char in pattern:
        if char in " \t#\\":
            escaped.append("\\")
        escaped.append(char)
    return "".join(escaped)


def _pattern_token(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    pattern, _attrs = _split_attribute_line(stripped)
    if not pattern:
        return None
    return pattern


def _split_attribute_line(line: str) -> tuple[str, list[str]]:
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
    if not tokens:
        return "", []
    return tokens[0], tokens[1:]


def _apply_driver(line: str, driver: str) -> str:
    pattern, attrs = _split_attribute_line(line.strip())
    attrs = _replace_attribute(attrs, "diff", driver)
    attrs = _replace_attribute(attrs, "merge", driver)
    return " ".join([pattern, *attrs])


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


def _error(message: str) -> None:
    import sys

    print(f"anygit: {message}", file=sys.stderr)
