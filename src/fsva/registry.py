"""Name -> item registries: the way to extend fsva without editing the core."""

from __future__ import annotations

import importlib
import re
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


MAX_NAME = 64  # plugin and target names
_MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*")


def load_plugins(env: Mapping[str, str]) -> None:
    """Import each dotted module in FSVA_PLUGINS (comma separated); a module registers itself on import.

    Off unless the variable is set. A plugin is arbitrary code that runs with the worker's rights.
    Errors name the variable, the entry index or the plugin, and never the value or exception text.
    """
    raw = env.get("FSVA_PLUGINS")
    if not raw:
        return
    mods = [m.strip() for m in raw.split(",")]
    for i, mod in enumerate(mods):
        if len(mod) > MAX_NAME or not _MODULE.fullmatch(mod):
            raise SystemExit(
                f"FSVA_PLUGINS: entry {i} is not a dotted module name of at most {MAX_NAME} characters"
            )
    for mod in mods:
        try:
            importlib.import_module(mod)
        except KeyboardInterrupt:
            raise
        except BaseException as e:  # a plugin may call sys.exit("text"): report the type only
            raise SystemExit(f"FSVA_PLUGINS: cannot import {mod}: {type(e).__name__}") from None
