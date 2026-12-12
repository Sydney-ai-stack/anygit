"""Discover public format adapters.

Every public submodule of ``anygit.adapters`` (names that do not start with
``_``) is imported. The module-level ``ADAPTER`` instance is registered.
``_template`` is skipped, so the template does not register itself.
"""

from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

from anygit.adapter import Adapter

_CACHE: list[Adapter] | None = None


def discover() -> list[Adapter]:
    """Return the registered adapters in module-name order."""
    global _CACHE
    if _CACHE is None:
        _CACHE = _load()
    return list(_CACHE)


def reset() -> None:
    """Drop the discovery cache."""
    global _CACHE
    _CACHE = None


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


def _load() -> list[Adapter]:
    import anygit.adapters as package

    modules = [
        module
        for module in pkgutil.iter_modules(package.__path__)
        if not module.name.startswith("_")
    ]
    modules.sort(key=lambda module: module.name)
    found: list[Adapter] = []
    seen: set[str] = set()
    for module in modules:
        imported = importlib.import_module(f"{package.__name__}.{module.name}")
        adapter = getattr(imported, "ADAPTER", None)
        if not isinstance(adapter, Adapter):
            raise TypeError(
                f"{package.__name__}.{module.name} must define ADAPTER as an "
                "Adapter instance"
            )
        if adapter.id in seen:
            continue
        seen.add(adapter.id)
        found.append(adapter)
    return found
