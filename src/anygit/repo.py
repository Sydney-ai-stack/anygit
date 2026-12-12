"""Wire ``.gitattributes`` and repo-local git config for detected files."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from anygit import registry
from anygit.adapter import Adapter
from anygit.registry import attribute_pattern, canonical_extension, path_matches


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
        lines = {
            pattern: f"{pattern} diff=anygit-{item.adapter.id} merge=anygit-{item.adapter.id}"
            for item in wired
            for pattern in item.patterns
        }
        update_gitattributes(path, lines)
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

    ``.git`` is skipped. An ``.asc`` file counts only when it starts with
    ``Version 4`` or contains ``SYMATTR``.
    """
    adapters = registry.discover()
    hits: dict[str, set[str]] = {adapter.id: set() for adapter in adapters}
    by_adapter = {adapter.id: adapter for adapter in adapters}
    for file_path in iter_files(root):
        for adapter in adapters:
            for extension in adapter.extensions:
                if not path_matches(file_path.name, extension):
                    continue
                if canonical_extension(extension).lower() == ".asc" and not is_spice_sheet(
                    file_path
                ):
                    continue
                hits[adapter.id].add(attribute_pattern(extension))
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
    """Yield files under ``root``, pruning every ``.git`` directory."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [name for name in dirnames if name != ".git"]
        for name in filenames:
            yield Path(dirpath) / name


def is_spice_sheet(path: Path) -> bool:
    """True when an ``.asc`` file looks like an LTspice sheet."""
    try:
        raw = path.read_bytes()
    except OSError:
        return False
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text = raw.decode("utf-8", errors="replace")
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.startswith("Version 4") or "SYMATTR" in text


def update_gitattributes(root: Path, lines: dict[str, str]) -> None:
    """Insert or replace attribute lines keyed by pattern.

    ``lines`` maps a pattern such as ``*.kicad_sch`` to the full line.
    Unrelated lines are preserved. An empty map does not create a file.
    """
    if not lines:
        return
    path = root / ".gitattributes"
    existing: list[str] = []
    if path.exists():
        existing = path.read_text(encoding="utf-8").splitlines()
    written: set[str] = set()
    output: list[str] = []
    for line in existing:
        token = _pattern_token(line)
        if token is not None and token in lines:
            if token not in written:
                output.append(lines[token])
                written.add(token)
            continue
        output.append(line)
    for pattern in sorted(lines):
        if pattern not in written:
            output.append(lines[pattern])
    text = "\n".join(output)
    if output:
        text += "\n"
    path.write_text(text, encoding="utf-8")


def configure_adapter(root: Path, adapter: Adapter) -> None:
    """Repo-local textconv and merge driver for ``adapter.id``.

    textconv is read-only. Phase 1 does not install a clean or smudge filter,
    so committed bytes stay exactly as the engineering tool wrote them.
    """
    ident = adapter.id
    git(root, ["config", "--local", f"diff.anygit-{ident}.textconv", "anygit textconv"])
    git(root, ["config", "--local", f"diff.anygit-{ident}.cachetextconv", "true"])
    git(
        root,
        ["config", "--local", f"merge.anygit-{ident}.name", f"Anygit {ident} merge"],
    )
    git(
        root,
        [
            "config",
            "--local",
            f"merge.anygit-{ident}.driver",
            f"anygit merge-driver --format {ident} %O %A %B %P",
        ],
    )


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


def _pattern_token(line: str) -> str | None:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        return None
    return stripped.split()[0]


def _error(message: str) -> None:
    import sys

    print(f"anygit: {message}", file=sys.stderr)
