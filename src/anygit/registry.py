"""Discover public format adapters.

Every public submodule of ``anygit.adapters`` (names that do not start with
``_``) is imported when an adapter is requested, not when this package is
imported. Each plugin is loaded on its own. A module, spec, or entry point
that fails to load is skipped, and the others still register.

Also registered, without editing this package:

* ``*.toml`` specs in the ``anygit.adapters`` directory (tier a)
* entry points in the ``anygit.adapters`` group
* executables configured with repo-local ``anygit.adapter.<id>.command``

Adapter ids are shell-safe identifiers. Git runs the merge driver through
a shell, so an id that is not an identifier is never registered and never
interpolated into that command.

``load_spec`` loads one declarative spec from any path.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import sys
from collections.abc import Callable
from contextvars import ContextVar, Token
from pathlib import Path

from anygit.adapter import Adapter

_PACKAGED: list[Adapter] | None = None
_EXTERNAL: dict[str, list[Adapter]] = {}
_LOOKUP_ROOT: ContextVar[Path | None] = ContextVar("anygit_lookup_root", default=None)
_SAFE_ID = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def valid_adapter_id(value: object) -> bool:
    """True when ``value`` can be placed in a shell-interpreted driver command."""
    return isinstance(value, str) and _SAFE_ID.fullmatch(value) is not None


def discover() -> list[Adapter]:
    """Return registered adapters.

    Package modules, declarative specs, and entry points come first. External
    executables configured in the lookup root (the active ``init`` path, or
    the current directory) are appended. The first adapter with a given id
    wins, so a packaged adapter is not replaced by an entry point. A plugin
    that fails to load, or whose id is not a safe identifier, is omitted.
    """
    root = _LOOKUP_ROOT.get()
    if root is None:
        root = Path.cwd()
    return _combine(_realize(_packaged()), _realize(_load_external(root)))


def reset() -> None:
    """Drop the discovery cache."""
    global _PACKAGED
    _PACKAGED = None
    _EXTERNAL.clear()


def push_lookup_root(path: Path) -> Token[Path | None]:
    """Read external adapters from ``path`` until :func:`pop_lookup_root`."""
    return _LOOKUP_ROOT.set(path)


def pop_lookup_root(token: Token[Path | None]) -> None:
    _LOOKUP_ROOT.reset(token)


def load_spec(path: str | Path) -> Adapter:
    """Load a declarative TOML or YAML spec from ``path``."""
    from anygit.declarative import load_spec as load

    return load(path)


def by_id(adapter_id: str) -> Adapter | None:
    if not valid_adapter_id(adapter_id):
        return None
    for adapter in discover():
        if adapter.id == adapter_id:
            return adapter
    return None


def for_path(path: str | Path) -> Adapter | None:
    """Return the adapter whose extension matches ``path``, if any."""
    name = Path(path).name
    for adapter in discover():
        for extension in adapter.extensions:
            if path_matches(name, extension):
                return adapter
    return None


def canonical_extension(extension: str) -> str:
    """Return ``extension`` with a single leading dot, spelling preserved."""
    text = extension.strip()
    if not text.startswith("."):
        text = "." + text
    return text


def path_matches(name: str, extension: str) -> bool:
    """True when ``name`` ends with ``extension`` (case-insensitive)."""
    return name.lower().endswith(canonical_extension(extension).lower())


def attribute_pattern(extension: str) -> str:
    """Git attribute pattern for an adapter extension, for example ``*.kicad_sch``."""
    return "*" + canonical_extension(extension)


class _LazyAdapter(Adapter):
    """Import one plugin the first time it is used."""

    def __init__(self, loader: Callable[[], Adapter], label: str) -> None:
        self._loader = loader
        self.label = label
        self._adapter: Adapter | None = None
        self._error: BaseException | None = None
        self._warned = False

    def _get(self) -> Adapter:
        if self._error is not None:
            raise self._error
        if self._adapter is None:
            try:
                loaded = self._loader()
            except Exception as exc:
                self._error = exc
                raise
            if not isinstance(loaded, Adapter) or isinstance(loaded, _LazyAdapter):
                exc = TypeError(f"{self.label} did not return an Adapter")
                self._error = exc
                raise exc
            if not valid_adapter_id(getattr(loaded, "id", None)):
                exc = ValueError(
                    f"{self.label} has unsafe adapter id {getattr(loaded, 'id', None)!r}"
                )
                self._error = exc
                raise exc
            self._adapter = loaded
        return self._adapter

    @property
    def id(self) -> str:  # type: ignore[override]
        return self._get().id

    @property
    def extensions(self) -> tuple[str, ...]:
        return tuple(self._get().extensions)

    @property
    def tier(self) -> str:
        return self._get().tier

    def parse(self, data: bytes):
        return self._get().parse(data)

    def render(self, document, original: bytes | None = None) -> bytes:
        return self._get().render(document, original=original)

    def diff(self, before, after):
        return self._get().diff(before, after)

    def merge(self, base, ours, theirs):
        return self._get().merge(base, ours, theirs)


def _packaged() -> list[Adapter]:
    global _PACKAGED
    if _PACKAGED is None:
        importlib.invalidate_caches()
        _PACKAGED = _load_packaged()
    return list(_PACKAGED)


def _combine(primary: list[Adapter], extra: list[Adapter]) -> list[Adapter]:
    seen = {adapter.id for adapter in primary}
    combined = list(primary)
    for adapter in extra:
        if adapter.id in seen:
            continue
        seen.add(adapter.id)
        combined.append(adapter)
    return combined


def _realize(adapters: list[Adapter]) -> list[Adapter]:
    found: list[Adapter] = []
    seen: set[str] = set()
    for adapter in adapters:
        label = getattr(adapter, "label", "adapter")
        try:
            loaded = adapter._get() if isinstance(adapter, _LazyAdapter) else adapter
            if not isinstance(loaded, Adapter) or isinstance(loaded, _LazyAdapter):
                raise TypeError(f"{label} is not an Adapter")
            ident = loaded.id
            if not valid_adapter_id(ident):
                raise ValueError(f"unsafe adapter id {ident!r}")
        except Exception as exc:
            warned = isinstance(adapter, _LazyAdapter) and adapter._warned
            if isinstance(adapter, _LazyAdapter):
                adapter._warned = True
            if not warned:
                _warn(f"skipping {label}: {exc}")
            continue
        if ident in seen:
            continue
        seen.add(ident)
        found.append(loaded)
    return found


def _load_packaged() -> list[Adapter]:
    found: list[Adapter] = []
    found.extend(_load_package_modules())
    found.extend(_load_package_specs())
    found.extend(_load_entry_points())
    return found


def _load_package_modules() -> list[Adapter]:
    import anygit.adapters as package

    try:
        modules = [
            module
            for module in pkgutil.iter_modules(package.__path__)
            if not module.name.startswith("_")
        ]
    except Exception as exc:
        _warn(f"skipping package adapters: {exc}")
        return []
    modules.sort(key=lambda module: module.name)
    found: list[Adapter] = []
    for module in modules:
        module_name = f"{package.__name__}.{module.name}"
        found.append(_LazyAdapter(_module_loader(module_name), module_name))
    return found


def _module_loader(module_name: str) -> Callable[[], Adapter]:
    def load() -> Adapter:
        imported = importlib.import_module(module_name)
        adapter = getattr(imported, "ADAPTER", None)
        if not isinstance(adapter, Adapter):
            raise TypeError(
                f"{module_name} must define ADAPTER as an Adapter instance"
            )
        return adapter

    return load


def _load_package_specs() -> list[Adapter]:
    from anygit.declarative import load_spec
    import anygit.adapters as package

    found: list[Adapter] = []
    for entry in package.__path__:
        root = Path(entry)
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.toml")):
            if path.name.startswith("_"):
                continue
            try:
                found.append(load_spec(path))
            except Exception as exc:
                _warn(f"skipping spec {path.name}: {exc}")
    return found


def _load_entry_points() -> list[Adapter]:
    from importlib.metadata import entry_points

    found: list[Adapter] = []
    try:
        entries = list(entry_points(group="anygit.adapters"))
    except Exception as exc:
        _warn(f"skipping entry points: {exc}")
        return []
    for entry in entries:
        found.append(_LazyAdapter(_entry_loader(entry), f"entry point {entry.name}"))
    return found


def _entry_loader(entry: object) -> Callable[[], Adapter]:
    def load() -> Adapter:
        loaded = entry.load()  # type: ignore[attr-defined]
        if isinstance(loaded, type) and issubclass(loaded, Adapter):
            adapter = loaded()
        elif isinstance(loaded, Adapter):
            adapter = loaded
        elif callable(loaded):
            adapter = loaded()
        else:
            name = getattr(entry, "name", "entry point")
            raise TypeError(
                f"entry point {name} must be an Adapter, an Adapter subclass, "
                "or a zero-argument factory"
            )
        if not isinstance(adapter, Adapter):
            name = getattr(entry, "name", "entry point")
            raise TypeError(f"entry point {name} did not return an Adapter")
        return adapter

    return load


def _load_external(root: Path) -> list[Adapter]:
    key = str(root.resolve()) if root.exists() else str(root)
    cached = _EXTERNAL.get(key)
    if cached is not None:
        return cached
    loaded = _read_external(root)
    _EXTERNAL[key] = loaded
    return loaded


def _read_external(root: Path) -> list[Adapter]:
    import subprocess

    from anygit.external import ExternalAdapter

    if not root.exists():
        return []
    try:
        result = subprocess.run(
            ["git", "config", "--local", "--get-regexp", r"^anygit\.adapter\."],
            cwd=root,
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return []
    if result.returncode != 0 or not result.stdout.strip():
        return []
    grouped: dict[str, dict[str, str]] = {}
    for line in result.stdout.splitlines():
        if " " not in line:
            continue
        key, value = line.split(" ", 1)
        parts = key.split(".")
        if len(parts) < 4 or parts[0] != "anygit" or parts[1] != "adapter":
            continue
        grouped.setdefault(parts[2], {})[parts[3]] = value.strip()
    found: list[Adapter] = []
    for adapter_id in sorted(grouped):
        if not valid_adapter_id(adapter_id):
            _warn(f"ignoring external adapter with unsafe id {adapter_id!r}")
            continue
        fields = grouped[adapter_id]
        command = fields.get("command", "").strip()
        if not command:
            continue
        extensions = tuple(
            canonical_extension(part)
            for part in fields.get("extensions", "").replace(",", " ").split()
            if part.strip()
        )
        found.append(ExternalAdapter(adapter_id, extensions, command))
    return found


def _warn(message: str) -> None:
    print(f"anygit: {message}", file=sys.stderr)
