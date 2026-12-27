"""Name -> item registries: the way to extend fsva without editing the core."""

from __future__ import annotations

import importlib
from collections.abc import Mapping


class Registry[T]:
    def __init__(self, name: str):
        self.name = name
        self._items: dict[str, T] = {}

    def register(self, name: str, item: T) -> None:
        if name in self._items:
            raise ValueError(f"{self.name} {name!r} is already registered")
        self._items[name] = item

    def get(self, name: str) -> T:
        try:
            return self._items[name]
        except KeyError:
            raise KeyError(f"unknown {self.name} {name!r}; known: {', '.join(self.names())}") from None

    def names(self) -> list[str]:
        return sorted(self._items)


def select[T](reg: Registry[T], var: str, default: str, env: Mapping[str, str]) -> T:
    """The item named by env[var]; a bad name stops startup and names the variable."""
    try:
        return reg.get(env.get(var, default))
    except KeyError as e:
        raise SystemExit(f"{var}: {e.args[0]}") from e


def load_plugins(env: Mapping[str, str]) -> None:
    """Import each module in FSVA_PLUGINS (comma separated); a module registers itself on import."""
    for mod in (m.strip() for m in env.get("FSVA_PLUGINS", "").split(",") if m.strip()):
        try:
            importlib.import_module(mod)
        except Exception as e:
            raise SystemExit(f"FSVA_PLUGINS: cannot import {mod!r}: {e!r}") from e
