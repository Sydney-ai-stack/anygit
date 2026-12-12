"""Discover public format adapters.

Every public submodule of ``anygit.adapters`` (names that do not start with
``_``) is imported. The module-level ``ADAPTER`` instance is registered.
``_template`` is skipped, so the template does not register itself.

Also registered, without editing this package:

* ``*.toml`` specs in the ``anygit.adapters`` directory (tier a)
* entry points in the ``anygit.adapters`` group
* executables configured with repo-local ``anygit.adapter.<id>.command``

``load_spec`` loads one declarative spec from any path.
"""

from __future__ import annotations

import importlib
import pkgutil
from contextvars import ContextVar, Token
from pathlib import Path

from anygit.adapter import Adapter

_PACKAGED: list[Adapter] | None = None
_EXTERNAL: dict[str, list[Adapter]] = {}
_LOOKUP_ROOT: ContextVar[Path | None] = ContextVar("anygit_lookup_root", default=None)


def discover() -> list[Adapter]:
    """Return registered adapters.

    Package modules, declarative specs, and entry points come first. External
    executables configured in the lookup root (the active ``init`` path, or
    the current directory) are appended. The first adapter with a given id
    wins, so a packaged adapter is not replaced by an entry point.
    """
    packaged = _packaged()
    root = _LOOKUP_ROOT.get()
    if root is None:
        root = Path.cwd()
    return _combine(packaged, _load_external(root))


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
    """Git attribute pattern for an adapter extension, for example ``*.asc``."""
    return "*" + canonical_extension(extension)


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


def _load_packaged() -> list[Adapter]:
    found: list[Adapter] = []
    seen: set[str] = set()

    def add(adapter: Adapter) -> None:
        if not isinstance(adapter, Adapter):
            raise TypeError("discovered object is not an Adapter")
        if adapter.id in seen:
            return
        seen.add(adapter.id)
        found.append(adapter)

    for adapter in _load_package_modules():
        add(adapter)
    for adapter in _load_package_specs():
        add(adapter)
    for adapter in _load_entry_points():
        add(adapter)
    return found


def _load_package_modules() -> list[Adapter]:
    import anygit.adapters as package

    modules = [
        module
        for module in pkgutil.iter_modules(package.__path__)
        if not module.name.startswith("_")
    ]
    modules.sort(key=lambda module: module.name)
    found: list[Adapter] = []
    for module in modules:
        imported = importlib.import_module(f"{package.__name__}.{module.name}")
        adapter = getattr(imported, "ADAPTER", None)
        if not isinstance(adapter, Adapter):
            raise TypeError(
                f"{package.__name__}.{module.name} must define ADAPTER as an "
                "Adapter instance"
            )
        found.append(adapter)
    return found


def _load_package_specs() -> list[Adapter]:
    from anygit.declarative import load_specs_in
    import anygit.adapters as package

    found: list[Adapter] = []
    for entry in package.__path__:
        found.extend(load_specs_in(entry))
    return found


def _load_entry_points() -> list[Adapter]:
    from importlib.metadata import entry_points

    found: list[Adapter] = []
    for entry in entry_points(group="anygit.adapters"):
        loaded = entry.load()
        if isinstance(loaded, type) and issubclass(loaded, Adapter):
            adapter = loaded()
        elif isinstance(loaded, Adapter):
            adapter = loaded
        elif callable(loaded):
            adapter = loaded()
        else:
            raise TypeError(
                f"entry point {entry.name} must be an Adapter, an Adapter "
                "subclass, or a zero-argument factory"
            )
        if not isinstance(adapter, Adapter):
            raise TypeError(f"entry point {entry.name} did not return an Adapter")
        found.append(adapter)
    return found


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
    found: list[ExternalAdapter] = []
    for adapter_id in sorted(grouped):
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
