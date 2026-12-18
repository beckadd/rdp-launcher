"""Qt6 / QML UI frontend package for RDP Launcher."""

from __future__ import annotations

from pathlib import Path

QML_DIR = Path(__file__).resolve().parent / "qml"


def qml_path(name: str) -> Path:
    return QML_DIR / name
