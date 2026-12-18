"""Plugin discovery and loading via importlib.metadata entry points."""

from __future__ import annotations

from collections.abc import Callable
from importlib.metadata import EntryPoint, entry_points
from typing import TypeVar

AUTH_GROUP = "rdp_launcher.auth"
SESSION_GROUP = "rdp_launcher.session"
UI_GROUP = "rdp_launcher.ui"

T = TypeVar("T")


def discover_plugins(group: str) -> dict[str, EntryPoint]:
    """Returns registered entry points for a plugin group, keyed by name."""
    return {ep.name: ep for ep in entry_points(group=group)}


def load_plugin(
    group: str,
    name: str | None = None,
    *,
    fallback: Callable[[], T] | None = None,
) -> T:
    """Loads and instantiates a plugin from entry points, or calls fallback if uninstalled."""
    eps = discover_plugins(group)
    if name is not None:
        if name in eps:
            return eps[name].load()()
        if fallback is not None:
            return fallback()
        raise LookupError(f"Plugin {name!r} not found in entry-point group {group!r}")

    if eps:
        first = next(iter(eps.values()))
        return first.load()()

    # shortcut: fallback for uninstalled PYTHONPATH=src runs; remove once editable install is required
    if fallback is not None:
        return fallback()
    raise LookupError(f"No plugins registered in entry-point group {group!r}")
