"""Find every Strategy subclass in the incubator.strategies package."""

from __future__ import annotations

import importlib
import inspect
import pkgutil

import incubator.strategies as strategies_pkg
from incubator.sdk.strategy import AnyStrategy, Strategy


def discover_strategies() -> dict[str, type[AnyStrategy]]:
    found: dict[str, type[AnyStrategy]] = {}
    for mod in pkgutil.iter_modules(strategies_pkg.__path__):
        if mod.name.startswith("_"):
            continue
        module = importlib.import_module(f"{strategies_pkg.__name__}.{mod.name}")
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if (
                issubclass(obj, Strategy)
                and obj is not Strategy
                and obj.__module__ == module.__name__
                and not inspect.isabstract(obj)
            ):
                name = getattr(obj, "name", None)
                if not name:
                    raise ValueError(f"{obj.__qualname__} in {module.__name__} has no `name`")
                if name in found:
                    raise ValueError(f"two strategies are named {name!r}")
                found[name] = obj
    return dict(sorted(found.items()))


def get_strategy(name: str) -> type[AnyStrategy]:
    all_ = discover_strategies()
    try:
        return all_[name]
    except KeyError:
        raise KeyError(f"unknown strategy {name!r}; available: {', '.join(all_)}") from None
