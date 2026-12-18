"""Tests for the Qt6 / QML UI workspace package, entry point, and controller."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from rdp_launcher import cli, plugins
from rdp_launcher.protocols import UiFrontend
from rdp_launcher_ui_gtk.app import GtkUiFrontend
from rdp_launcher_ui_qt import QML_DIR
from rdp_launcher_ui_qt.app import QtUiFrontend


def test_qt_frontend_satisfies_protocol_and_entry_point():
    assert isinstance(QtUiFrontend(), UiFrontend)
    assert isinstance(GtkUiFrontend(), UiFrontend)

    qt_pyproject = (
        Path(__file__).resolve().parent.parent
        / "packages"
        / "rdp-launcher-ui-qt"
        / "pyproject.toml"
    )
    meta = tomllib.loads(qt_pyproject.read_text(encoding="utf-8"))
    assert (
        meta["project"]["entry-points"]["rdp_launcher.ui"]["qt"]
        == "rdp_launcher_ui_qt.app:QtUiFrontend"
    )


def test_all_qml_files_present():
    expected = {
        "Main.qml",
        "AddAccountDialog.qml",
        "SessionSettingsTabs.qml",
        "PreferencesDialog.qml",
        "ConnectionSettingsDialog.qml",
    }
    actual = {p.name for p in QML_DIR.glob("*.qml")}
    assert actual == expected


def test_cli_parses_ui_flag_and_env(monkeypatch):
    seen: list[tuple[str, str | None]] = []

    class _StubUi:
        def run(self, *, auth, session) -> int:
            return 0

    def fake_load(group, name=None, fallback=None):
        seen.append((group, name))
        return _StubUi() if group == plugins.UI_GROUP else object()

    monkeypatch.setattr(cli, "load_plugin", fake_load)
    assert cli.main(["--ui", "qt"]) == 0
    assert (plugins.UI_GROUP, "qt") in seen

    seen.clear()
    monkeypatch.setenv("RDP_LAUNCHER_UI", "gtk")
    assert cli.main([]) == 0
    assert (plugins.UI_GROUP, "gtk") in seen


def test_qt_controller_settings_and_accounts(tmp_path, monkeypatch):
    pytest.importorskip("PySide6.QtCore")
    from rdp_launcher import config
    from rdp_launcher.auth import AvdAuthProvider
    from rdp_launcher.freerdp import FreeRdpSessionHandler
    from rdp_launcher.keyring import MemoryTokenStore
    from rdp_launcher_ui_qt.controller import LauncherController

    cfg_path = tmp_path / "config.json"
    monkeypatch.setattr(config, "default_config_path", lambda: cfg_path)
    monkeypatch.setattr(LauncherController, "refreshHardware", lambda self: None)

    ctrl = LauncherController(
        auth=AvdAuthProvider(MemoryTokenStore()),
        session=FreeRdpSessionHandler(),
    )
    ctrl.addAccount("alice@example.mil", "usgov", False)
    assert ctrl.selectedAccount == "alice@example.mil"
    assert len(ctrl.accounts) == 1

    ctrl.setSetting("", "scale", 200)
    assert ctrl.getSettings("")["scale"] == 200

    key = "avd:alice@example.mil:desk-1"
    ctrl.setSetting(key, "fullscreen", True)
    assert ctrl.getOverrideCount(key) == 1
    assert ctrl.getSettings(key)["fullscreen"] is True

    ctrl.resetOverrides(key)
    assert ctrl.getOverrideCount(key) == 0
    assert ctrl.getSettings(key)["fullscreen"] is False
