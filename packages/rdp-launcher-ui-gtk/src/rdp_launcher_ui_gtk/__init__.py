"""GTK4 / Libadwaita UI package and compiled Blueprint loader."""

from __future__ import annotations

from pathlib import Path

COMPILED_UI_DIR = Path(__file__).resolve().parent / "compiled"


def ui_path(name: str) -> str:
    return str(COMPILED_UI_DIR / name)
